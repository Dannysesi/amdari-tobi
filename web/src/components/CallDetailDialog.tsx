"use client";

import { useEffect, useRef, useState } from "react";
import { Pill } from "@/components/Pill";
import { callTypeLabel, formatDuration, formatMoney, formatTime } from "@/lib/format";
import type { CallDetail } from "@/lib/types";

export function CallDetailDialog({
  callId,
  isAdmin,
  onClose,
  onChanged,
  onToast,
}: {
  callId: string | null;
  isAdmin: boolean;
  onClose: () => void;
  onChanged: () => void;
  onToast: (msg: string) => void;
}) {
  const dlgRef = useRef<HTMLDialogElement>(null);
  const [detail, setDetail] = useState<CallDetail | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const dlg = dlgRef.current;
    if (!dlg) return;
    if (!callId) {
      if (dlg.open) dlg.close();
      setDetail(null);
      return;
    }
    if (!dlg.open) dlg.showModal();
    dlg.scrollTop = 0;
    setLoading(true);
    setError(null);
    fetch(`/api/calls/${encodeURIComponent(callId)}`, { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) throw new Error(`Failed to load call (${res.status})`);
        return (await res.json()) as CallDetail;
      })
      .then((data) => setDetail(data))
      .catch((err: unknown) => setError(err instanceof Error ? err.message : "Load error"))
      .finally(() => setLoading(false));
  }, [callId]);

  async function markFollowedUp() {
    if (!detail) return;
    setBusy(true);
    try {
      const res = await fetch(`/api/calls/${encodeURIComponent(detail.id)}/follow-up`, {
        method: "POST",
      });
      if (!res.ok) throw new Error("Could not mark followed up");
      onToast("Marked as followed up");
      onChanged();
      onClose();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  async function resendToCrm() {
    if (!detail) return;
    setBusy(true);
    try {
      const res = await fetch(`/api/calls/${encodeURIComponent(detail.id)}/resend-to-crm`, {
        method: "POST",
      });
      if (!res.ok) {
        const data = (await res.json().catch(() => ({}))) as { detail?: string };
        throw new Error(data.detail || "Could not resend to CRM");
      }
      onToast("Queued resend to CRM");
      onChanged();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  const canFollowUp =
    detail &&
    detail.status === "done" &&
    detail.type !== "onboarding" &&
    detail.type !== "browser_test" &&
    detail.outcome !== "Not interested" &&
    !detail.followed_up_at;

  const canResendCrm =
    isAdmin &&
    detail &&
    detail.type !== "browser_test" &&
    ["done", "failed", "blocked", "needs_review"].includes(detail.status);

  return (
    <dialog
      ref={dlgRef}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
    >
      {loading && <p className="mut">Loading call...</p>}
      {error && <p className="err-text">{error}</p>}
      {!loading && detail && (
        <>
          <h2>{detail.lead_name}</h2>
          <p className="mut" style={{ margin: "2px 0 12px" }}>
            {callTypeLabel(detail.type)}, {formatTime(detail.ended_at || detail.scheduled_at)}
            {detail.duration_seconds ? `, ${formatDuration(detail.duration_seconds)}` : ""}
            {detail.cost_usd !== null ? `, ${formatMoney(detail.cost_usd)}` : ""}
          </p>
          {detail.outcome ? (
            <Pill label={detail.outcome} />
          ) : (
            <Pill label={detail.status} tone={detail.status === "blocked" ? "hot" : "gr"} />
          )}
          {detail.summary && <p style={{ margin: "12px 0" }}>{detail.summary}</p>}
          <p>
            <b>Next step:</b> {detail.next_step}
          </p>
          {detail.phone_e164 && (
            <p className="sm mut" style={{ marginTop: 6 }}>
              Phone:{" "}
              <a className="tel-link" href={`tel:${detail.phone_e164}`}>
                {detail.phone_e164}
              </a>
            </p>
          )}
          {detail.type !== "browser_test" && (
            <p className="sm mut" style={{ marginTop: 6 }}>
              CRM delivery:{" "}
              {detail.crm_synced_at
                ? `Delivered ${formatTime(detail.crm_synced_at)}`
                : detail.crm_last_error
                  ? `Retrying (${detail.crm_last_error})`
                  : "Pending"}
            </p>
          )}
          {detail.recording_url && (
            <div style={{ margin: "12px 0" }}>
              <audio
                controls
                preload="none"
                style={{ width: "100%" }}
                src={`/api/calls/${encodeURIComponent(detail.id)}/recording`}
              />
            </div>
          )}
          <div className="talk">
            {detail.transcript && detail.transcript.length > 0 ? (
              detail.transcript.map((line, idx) => (
                <p key={idx}>
                  {line.speaker ? <b>{line.speaker}</b> : null}
                  {line.text}
                </p>
              ))
            ) : (
              <p className="mut">No transcript recorded.</p>
            )}
          </div>
          <div className="bar" style={{ margin: 0 }}>
            {canFollowUp && (
              <button className="btn main" disabled={busy} onClick={() => void markFollowedUp()}>
                Advisor followed up
              </button>
            )}
            {canResendCrm && (
              <button className="btn" disabled={busy} onClick={() => void resendToCrm()}>
                Send again to CRM
              </button>
            )}
            <button className="btn" onClick={onClose}>
              Close
            </button>
          </div>
        </>
      )}
      {!loading && !detail && (
        <div className="bar" style={{ margin: "12px 0 0" }}>
          <button className="btn" onClick={onClose}>
            Close
          </button>
        </div>
      )}
    </dialog>
  );
}
