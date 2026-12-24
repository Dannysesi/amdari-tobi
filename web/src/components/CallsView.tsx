"use client";

import { useRouter } from "next/navigation";
import { useCallback, useState } from "react";
import { CallDetailDialog } from "@/components/CallDetailDialog";
import { Pill } from "@/components/Pill";
import { useVisibilityPolling } from "@/components/usePolling";
import { OUTCOME_OPTIONS, formatDuration, formatTime } from "@/lib/format";
import type { CallSummary, PaginatedResponse } from "@/lib/types";

export function CallsView({
  initial,
  initialOutcome,
  initialCallId,
  isAdmin,
}: {
  initial: PaginatedResponse<CallSummary>;
  initialOutcome: string;
  initialCallId: string | null;
  isAdmin: boolean;
}) {
  const router = useRouter();
  const [data, setData] = useState(initial);
  const [outcome, setOutcome] = useState(initialOutcome);
  const [page, setPage] = useState(initial.page);
  const [selectedId, setSelectedId] = useState<string | null>(initialCallId);
  const [toast, setToast] = useState("");

  function showToast(msg: string) {
    setToast(msg);
    setTimeout(() => setToast((curr) => (curr === msg ? "" : curr)), 2600);
  }

  const load = useCallback(async (nextOutcome: string, nextPage: number) => {
    const qs = new URLSearchParams();
    if (nextOutcome) qs.set("outcome", nextOutcome);
    qs.set("page", String(nextPage));
    const res = await fetch(`/api/dashboard/calls?${qs.toString()}`, { cache: "no-store" });
    if (res.ok) setData((await res.json()) as PaginatedResponse<CallSummary>);
  }, []);

  useVisibilityPolling(() => load(outcome, page), 5000);

  function handleFilterChange(val: string) {
    setOutcome(val);
    setPage(1);
    const qs = val ? `?outcome=${encodeURIComponent(val)}` : "";
    router.replace(`/calls${qs}`, { scroll: false });
    void load(val, 1);
  }

  const totalPages = Math.max(1, Math.ceil(data.total / data.page_size));

  return (
    <>
      <div className="bar">
        <select
          className="f"
          aria-label="Outcome"
          value={outcome}
          onChange={(e) => handleFilterChange(e.target.value)}
        >
          <option value="">All outcomes</option>
          {OUTCOME_OPTIONS.map((o) => (
            <option key={o} value={o}>
              {o}
            </option>
          ))}
        </select>
        <span className="mut">
          {data.total} call{data.total === 1 ? "" : "s"}. Click one to read it.
        </span>
      </div>

      {data.items.length === 0 ? (
        <div className="card mut">Nothing here yet.</div>
      ) : (
        <div className="tw">
          <table>
            <thead>
              <tr>
                <th>Lead</th>
                <th>When</th>
                <th>Length</th>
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
                    <small>
                      {c.source || "CRM"}, {c.region}
                    </small>
                  </td>
                  <td className="nw">{formatTime(c.ended_at || c.scheduled_at)}</td>
                  <td className="nw">{formatDuration(c.duration_seconds)}</td>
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
              void load(outcome, p);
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
              void load(outcome, p);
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
        onChanged={() => void load(outcome, page)}
        onToast={showToast}
      />

      <div className={`toast${toast ? " on" : ""}`} role="status">
        {toast}
      </div>
    </>
  );
}
