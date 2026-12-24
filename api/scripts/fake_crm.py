#!/usr/bin/env python3
"""Minimal CRM simulator for local development against Amdari AI Call System.

Usage:
  Send a signed lead.created webhook:
    python scripts/fake_crm.py send \
      --url http://localhost:8000/v1/webhooks/crm \
      --secret "$CRM_INBOUND_SECRET" \
      --external-id 8841 \
      --first-name Ada \
      --phone +442079460123 \
      --country GB \
      --programme "Data Analytics"

  Run a signed call.completed receiver:
    python scripts/fake_crm.py receive \
      --port 9001 \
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
        "event_id": args.event_id or f"lead-{args.external_id}-created",
        "occurred_at": now_iso,
        "lead": {
            "external_id": args.external_id,
            "first_name": args.first_name,
            "last_name": args.last_name,
            "phone": args.phone,
            "email": args.email,
            "country": args.country.upper(),
            "programme": args.programme,
            "source": args.source,
            "created_at": args.created_at or now_iso,
            "consent": not args.no_consent,
            "consent_wording": None if args.no_consent else "Demo consent wording",
            "consent_at": None if args.no_consent else now_iso,
            "consent_source": None if args.no_consent else "https://example.com/form",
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
        f"Listening for signed call.completed webhooks on http://127.0.0.1:{args.port}",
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
    p_send.add_argument("--external-id", required=True)
    p_send.add_argument("--first-name", required=True)
    p_send.add_argument("--last-name", default=None)
    p_send.add_argument("--phone", required=True)
    p_send.add_argument("--email", default=None)
    p_send.add_argument("--country", default="GB")
    p_send.add_argument("--programme", default="Data Analytics")
    p_send.add_argument("--source", default="CRM")
    p_send.add_argument("--created-at", default=None)
    p_send.add_argument("--event-id", default=None)
    p_send.add_argument("--no-consent", action="store_true")
    p_send.set_defaults(func=cmd_send)

    p_recv = sub.add_parser("receive", help="Receive and verify call.completed webhooks")
    p_recv.add_argument("--port", type=int, default=9001)
    p_recv.add_argument("--secret", required=True)
    p_recv.set_defaults(func=cmd_receive)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
