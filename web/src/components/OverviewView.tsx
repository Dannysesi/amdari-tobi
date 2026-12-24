"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { Pill } from "@/components/Pill";
import { useVisibilityPolling } from "@/components/usePolling";
import { formatMoney, formatTime } from "@/lib/format";
import type { OverviewData } from "@/lib/types";

function connPill(label: string, ok: boolean | null, detail: string) {
  if (ok === true) return { text: label, tone: "ok" as const, detail };
  if (ok === false) return { text: label, tone: "hot" as const, detail };
  return { text: label, tone: "gr" as const, detail };
}

export function OverviewView({ initial }: { initial: OverviewData }) {
  const [data, setData] = useState(initial);

  const refresh = useCallback(async () => {
    const res = await fetch("/api/dashboard/overview", { cache: "no-store" });
    if (res.ok) setData((await res.json()) as OverviewData);
  }, []);

  useVisibilityPolling(refresh, 5000);

  const { kpis, outcomes, health } = data;
  const maxCount = Math.max(1, ...outcomes.map((o) => o.count));

  const cards = [
    [String(kpis.calls_made), "Calls made, last 7 days"],
    [
      kpis.connected_pct === null ? "–" : `${kpis.connected_pct}%`,
      "Connected to the right person",
    ],
    [String(kpis.interested_count), "Interested or highly interested"],
    [String(kpis.asked_person_count), "Asked for a person"],
    [
      kpis.avg_connected_minutes === null ? "–" : `${kpis.avg_connected_minutes.toFixed(1)} min`,
      "Average connected call",
    ],
    [String(kpis.followups_waiting), "Follow-ups waiting"],
    [formatMoney(kpis.cost_per_call_usd), "Cost per call"],
    [formatMoney(kpis.cost_per_connected_usd), "Cost per connected call"],
  ];

  const connections = [
    {
      name: "CRM (incoming)",
      ...connPill(
        health.crm_inbound.last_event_at ? "Working" : "No events yet",
        health.crm_inbound.last_event_at ? true : null,
        health.crm_inbound.last_event_at
          ? `Last: ${formatTime(health.crm_inbound.last_event_at)}`
          : "Waiting for first webhook"
      ),
    },
    {
      name: "CRM (outgoing)",
      ...connPill(
        !health.crm_outbound.configured
          ? "Not connected"
          : health.crm_outbound.status === "connected"
            ? "Working"
            : "Waiting",
        !health.crm_outbound.configured
          ? null
          : health.crm_outbound.status === "connected"
            ? true
            : null,
        health.crm_outbound.last_delivered_at
          ? `Last: ${formatTime(health.crm_outbound.last_delivered_at)}`
          : health.crm_outbound.configured
            ? `${health.crm_outbound.pending_count} pending`
            : "CRM_WEBHOOK_URL not set"
      ),
    },
    {
      name: "Payments",
      ...connPill(
        health.payments.last_event_at ? "Working" : "No events yet",
        health.payments.last_event_at ? true : null,
        health.payments.last_event_at
          ? `Last: ${formatTime(health.payments.last_event_at)}`
          : "Waiting for first payment"
      ),
    },
    {
      name: "Voice (Retell)",
      ...connPill(
        health.paused
          ? "Paused"
          : health.retell.last_event_at
            ? "Working"
            : "No events yet",
        health.paused ? false : health.retell.last_event_at ? true : null,
        health.retell.last_event_at
          ? `Last: ${formatTime(health.retell.last_event_at)}`
          : "No Retell webhook received yet"
      ),
    },
    {
      name: "Worker",
      ...connPill(
        health.worker.ok ? "Working" : "Offline",
        health.worker.ok ? true : false,
        health.worker.last_heartbeat_at
          ? `Heartbeat: ${formatTime(health.worker.last_heartbeat_at)}`
          : "No heartbeat seen"
      ),
    },
    {
      name: "Database",
      ...connPill(health.database.ok ? "Working" : "Down", health.database.ok, "PostgreSQL"),
    },
  ];

  return (
    <>
      <div className="kpis">
        {cards.map(([val, label]) => (
          <div className="card" key={label}>
            <b>{val}</b>
            <span>{label}</span>
          </div>
        ))}
      </div>

      <div className="two">
        <div className="card">
          <h2>How calls end</h2>
          <p className="mut sm" style={{ margin: "2px 0 10px" }}>
            Click one to see the calls.
          </p>
          {outcomes.map((o) => (
            <Link
              key={o.outcome}
              href={`/calls?outcome=${encodeURIComponent(o.outcome)}`}
              className="out"
            >
              <span>{o.outcome}</span>
              <span className="meter">
                <i style={{ width: `${(o.count / maxCount) * 100}%` }} />
              </span>
              <b>{o.count}</b>
            </Link>
          ))}
        </div>

        <div className="card">
          <h2>Connections</h2>
          <p className="mut sm" style={{ margin: "2px 0 6px" }}>
            Live checks from the API and worker.
          </p>
          {connections.map((c) => (
            <div className="row" key={c.name}>
              <div>
                <div>{c.name}</div>
                <small className="mut">{c.detail}</small>
              </div>
              <Pill label={c.text} tone={c.tone} />
            </div>
          ))}
        </div>
      </div>
    </>
  );
}
