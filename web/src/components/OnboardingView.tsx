"use client";

import { useCallback, useState } from "react";
import { CallDetailDialog } from "@/components/CallDetailDialog";
import { Pill } from "@/components/Pill";
import { useVisibilityPolling } from "@/components/usePolling";
import { formatTime } from "@/lib/format";
import type { CallSummary, PaginatedResponse } from "@/lib/types";

export function OnboardingView({
  initial,
  isAdmin,
}: {
  initial: PaginatedResponse<CallSummary>;
  isAdmin: boolean;
}) {
  const [data, setData] = useState(initial);
  const [page, setPage] = useState(initial.page);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [toast, setToast] = useState("");

  function showToast(msg: string) {
    setToast(msg);
    setTimeout(() => setToast((curr) => (curr === msg ? "" : curr)), 2600);
  }

  const load = useCallback(async (nextPage: number) => {
    const res = await fetch(`/api/dashboard/onboarding?page=${nextPage}`, { cache: "no-store" });
    if (res.ok) setData((await res.json()) as PaginatedResponse<CallSummary>);
  }, []);

  useVisibilityPolling(() => load(page), 5000);

  const totalPages = Math.max(1, Math.ceil(data.total / data.page_size));

  return (
    <>
      <p className="mut" style={{ marginBottom: 14 }}>
        These calls start only after Amdari&apos;s backend confirms a successful payment.
      </p>

      {data.items.length === 0 ? (
        <div className="card mut">Nothing here yet.</div>
      ) : (
        <div className="tw">
          <table>
            <thead>
              <tr>
                <th>Intern</th>
                <th>When</th>
                <th>Outcome</th>
                <th>Summary</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((c) => (
                <tr
                  key={c.id}
                  data-clickable="true"
                  tabIndex={0}
                  onClick={() => setSelectedId(c.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setSelectedId(c.id);
                    }
                  }}
                >
                  <td>
                    <b>{c.lead_name}</b>
                    <small>{c.programme || "Programme"}</small>
                  </td>
                  <td className="nw">{formatTime(c.ended_at || c.scheduled_at)}</td>
                  <td>{c.outcome ? <Pill label={c.outcome} /> : <Pill label={c.status} />}</td>
                  <td>{c.summary || "–"}</td>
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

      <CallDetailDialog
        callId={selectedId}
        isAdmin={isAdmin}
        onClose={() => setSelectedId(null)}
        onChanged={() => void load(page)}
        onToast={showToast}
      />

      <div className={`toast${toast ? " on" : ""}`} role="status">
        {toast}
      </div>
    </>
  );
}
