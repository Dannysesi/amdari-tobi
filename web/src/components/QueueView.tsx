"use client";

import { useCallback, useState } from "react";
import { Pill } from "@/components/Pill";
import { useVisibilityPolling } from "@/components/usePolling";
import { STATUS_LABEL, STATUS_TONE, callTypeLabel, formatTime } from "@/lib/format";
import type { CallMode, QueueData } from "@/lib/types";

export function QueueView({
  initial,
  callMode,
  isAdmin,
}: {
  initial: QueueData;
  callMode: CallMode;
  isAdmin: boolean;
}) {
  const [data, setData] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState("");

  function showToast(msg: string) {
    setToast(msg);
    setTimeout(() => setToast((curr) => (curr === msg ? "" : curr)), 2600);
  }

  const load = useCallback(async () => {
    const res = await fetch("/api/dashboard/queue", { cache: "no-store" });
    if (res.ok) setData((await res.json()) as QueueData);
  }, []);

  useVisibilityPolling(load, 5000);

  async function sendBurst() {
    setBusy(true);
    try {
      const res = await fetch("/api/demo/burst", { method: "POST" });
      if (!res.ok) throw new Error("Failed to send demo burst");
      showToast("Sent 12 demo leads");
      await load();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  async function callNow(id: string) {
    setBusy(true);
    try {
      const res = await fetch("/api/demo/call-now", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ call_id: id }),
      });
      if (!res.ok) throw new Error("Could not move call forward");
      showToast("Moved to next free line");
      await load();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  async function cancelCall(id: string) {
    setBusy(true);
    try {
      const res = await fetch(`/api/calls/${encodeURIComponent(id)}/cancel`, {
        method: "POST",
      });
      if (!res.ok) throw new Error("Could not cancel call");
      showToast("Call cancelled");
      await load();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  const nowMs = Date.now();

  return (
    <>
      <div className="bar">
        {callMode === "simulate" && (
          <button className="btn" disabled={busy} onClick={() => void sendBurst()}>
            Send 12 leads at once
          </button>
        )}
        <span className="mut">
          {data.max_lines} calls at a time. The rest wait their turn.
        </span>
      </div>

      {data.active.length === 0 ? (
        <div className="card mut">Nothing here yet.</div>
      ) : (
        <div className="tw">
          <table>
            <thead>
              <tr>
                <th>Person</th>
                <th>Call</th>
                <th>State</th>
                <th>When</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.active.map((c) => {
                const isFuture = new Date(c.scheduled_at).getTime() > nowMs;
                const stateLabel =
                  data.paused && c.status === "queued"
                    ? "Paused"
                    : STATUS_LABEL[c.status] || c.status;
                const stateTone =
                  data.paused && c.status === "queued"
                    ? "hot"
                    : STATUS_TONE[c.status] || "gr";
                return (
                  <tr key={c.id}>
                    <td>
                      <b>{c.lead_name}</b>
                      <small>
                        {c.source || "CRM"}, {c.region}
                      </small>
                    </td>
                    <td>{callTypeLabel(c.type)}</td>
                    <td>
                      <Pill label={stateLabel} tone={stateTone} />
                    </td>
                    <td className="nw">
                      {c.status === "dialing" || c.status === "in_call"
                        ? "Now"
                        : isFuture
                          ? formatTime(c.scheduled_at)
                          : "Next free line"}
                    </td>
                    <td className="nw">
                      <div style={{ display: "flex", gap: 6 }}>
                        {callMode === "simulate" && c.status === "queued" && isFuture && (
                          <button
                            className="btn sm"
                            disabled={busy}
                            onClick={() => void callNow(c.id)}
                          >
                            Call now (demo)
                          </button>
                        )}
                        {isAdmin && c.status === "queued" && (
                          <button
                            className="btn sm"
                            disabled={busy}
                            onClick={() => void cancelCall(c.id)}
                          >
                            Cancel
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {data.blocked.length > 0 && (
        <>
          <h2 style={{ margin: "26px 0 12px" }}>Not called</h2>
          <div className="tw">
            <table>
              <thead>
                <tr>
                  <th>Person</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                {data.blocked.map((c) => (
                  <tr key={c.id}>
                    <td>
                      <b>{c.lead_name}</b>
                      <small>
                        {c.source || "CRM"}, {c.region}
                      </small>
                    </td>
                    <td>{c.block_reason || c.summary || "Blocked"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      <div className={`toast${toast ? " on" : ""}`} role="status">
        {toast}
      </div>
    </>
  );
}
