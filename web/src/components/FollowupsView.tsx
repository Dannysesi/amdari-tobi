"use client";

import { useCallback, useState } from "react";
import { CallDetailDialog } from "@/components/CallDetailDialog";
import { Pill } from "@/components/Pill";
import { useVisibilityPolling } from "@/components/usePolling";
import type { CallSummary, PaginatedResponse } from "@/lib/types";

export function FollowupsView({
  initial,
  isAdmin,
}: {
  initial: PaginatedResponse<CallSummary>;
  isAdmin: boolean;
}) {
  const [data, setData] = useState(initial);
  const [page, setPage] = useState(initial.page);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [toast, setToast] = useState("");

  function showToast(msg: string) {
    setToast(msg);
    setTimeout(() => setToast((curr) => (curr === msg ? "" : curr)), 2600);
  }

  const load = useCallback(async (nextPage: number) => {
    const res = await fetch(`/api/dashboard/followups?page=${nextPage}`, { cache: "no-store" });
    if (res.ok) setData((await res.json()) as PaginatedResponse<CallSummary>);
  }, []);

  useVisibilityPolling(() => load(page), 5000);

  async function markFollowedUp(id: string) {
    setBusyId(id);
    try {
      const res = await fetch(`/api/calls/${encodeURIComponent(id)}/follow-up`, {
        method: "POST",
      });
      if (!res.ok) throw new Error("Failed to mark followed up");
      showToast("Marked as followed up");
      await load(page);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusyId(null);
    }
  }

  const totalPages = Math.max(1, Math.ceil(data.total / data.page_size));

  return (
    <>
      <p className="mut" style={{ marginBottom: 14 }}>
        What the call system suggests. Advisors call in CloudTalk via the phone link, and marking
        followed up cancels any waiting AI retry.
      </p>

      {data.items.length === 0 ? (
        <div className="card mut">Nothing here yet.</div>
      ) : (
        <div className="tw">
          <table>
            <thead>
              <tr>
                <th>Lead</th>
                <th>Outcome</th>
                <th>Suggested next step</th>
                <th>Phone</th>
                <th>Followed up</th>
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
                  <td>{c.outcome ? <Pill label={c.outcome} /> : <Pill label={c.status} />}</td>
                  <td>{c.next_step}</td>
                  <td
                    className="nw"
                    onClick={(e) => e.stopPropagation()}
                  >
                    {c.phone_e164 ? (
                      <a className="tel-link" href={`tel:${c.phone_e164}`}>
                        {c.phone_e164}
                      </a>
                    ) : (
                      <span className="mut">–</span>
                    )}
                  </td>
                  <td
                    className="nw"
                    onClick={(e) => e.stopPropagation()}
                  >
                    {c.followed_up_at ? (
                      <Pill label="Yes" tone="ok" />
                    ) : (
                      <button
                        className="btn sm"
                        disabled={busyId === c.id}
                        onClick={() => void markFollowedUp(c.id)}
                      >
                        Mark done
                      </button>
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
