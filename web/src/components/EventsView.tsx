"use client";

import { useCallback, useState } from "react";
import { Pill } from "@/components/Pill";
import { useVisibilityPolling } from "@/components/usePolling";
import { formatTime } from "@/lib/format";
import type { CallMode, EventRow, PaginatedResponse } from "@/lib/types";

export function EventsView({
  initial,
  callMode,
}: {
  initial: PaginatedResponse<EventRow>;
  callMode: CallMode;
}) {
  const [data, setData] = useState(initial);
  const [page, setPage] = useState(initial.page);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState("");

  function showToast(msg: string) {
    setToast(msg);
    setTimeout(() => setToast((curr) => (curr === msg ? "" : curr)), 2600);
  }

  const load = useCallback(async (nextPage: number) => {
    const res = await fetch(`/api/dashboard/events?page=${nextPage}`, { cache: "no-store" });
    if (res.ok) setData((await res.json()) as PaginatedResponse<EventRow>);
  }, []);

  useVisibilityPolling(() => load(page), 5000);

  async function sendRepeat() {
    setBusy(true);
    try {
      const res = await fetch("/api/demo/repeat", { method: "POST" });
      if (!res.ok) throw new Error("Failed to repeat last lead");
      showToast("Repeat sent (ignored safely)");
      await load(1);
      setPage(1);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  const totalPages = Math.max(1, Math.ceil(data.total / data.page_size));

  return (
    <>
      <div className="bar">
        {callMode === "simulate" && (
          <button className="btn" disabled={busy} onClick={() => void sendRepeat()}>
            Send the last lead twice
          </button>
        )}
        <span className="mut">A repeat is ignored, so nobody gets two calls.</span>
      </div>

      {data.items.length === 0 ? (
        <div className="card mut">Nothing here yet.</div>
      ) : (
        <div className="tw">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>From and to</th>
                <th>Event</th>
                <th>Person</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((e) => (
                <tr key={e.id}>
                  <td className="nw">{formatTime(e.created_at)}</td>
                  <td className="nw">{e.direction}</td>
                  <td>
                    <code>{e.name}</code>
                  </td>
                  <td>{e.person || "–"}</td>
                  <td>
                    {e.is_problem ? (
                      <Pill label={e.result} tone="hot" wrap />
                    ) : (
                      e.result
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {totalPages > 1 && (
        <div className="pager">
          <button
            className="btn sm"
            disabled={page <= 1}
            onClick={() => {
              const p = page - 1;
              setPage(p);
              void load(p);
            }}
          >
            Previous
          </button>
          <span className="mut sm">
            Page {page} of {totalPages}
          </span>
          <button
            className="btn sm"
            disabled={page >= totalPages}
            onClick={() => {
              const p = page + 1;
              setPage(p);
              void load(p);
            }}
          >
            Next
          </button>
        </div>
      )}

      <div className={`toast${toast ? " on" : ""}`} role="status">
        {toast}
      </div>
    </>
  );
}
