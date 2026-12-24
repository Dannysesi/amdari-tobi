"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { OUTCOME_OPTIONS } from "@/lib/format";
import type { CallMode } from "@/lib/types";

const TABS = [
  { href: "/", label: "Overview" },
  { href: "/calls", label: "Calls" },
  { href: "/follow-ups", label: "Follow-ups" },
  { href: "/onboarding", label: "Onboarding" },
  { href: "/queue", label: "Queue" },
  { href: "/events", label: "Events" },
  { href: "/settings", label: "Settings" },
];

export function AppShell({
  callMode,
  paused,
  pauseReason,
  queueCount,
  userEmail,
  isAdmin,
  signOutAction,
  children,
}: {
  callMode: CallMode;
  paused: boolean;
  pauseReason: string | null;
  queueCount: number;
  userEmail: string;
  isAdmin: boolean;
  signOutAction: () => Promise<void>;
  children: React.ReactNode;
}) {
  const pathname = usePathname();
  const router = useRouter();
  const leadDlgRef = useRef<HTMLDialogElement>(null);
  const [toast, setToast] = useState("");
  const [busy, setBusy] = useState(false);

  // New demo lead modal fields (simulate mode only)
  const [leadName, setLeadName] = useState("Ada Marsh");
  const [leadRegion, setLeadRegion] = useState<"EU" | "NA">("EU");
  const [leadConsent, setLeadConsent] = useState("1");
  const [leadOutcome, setLeadOutcome] = useState("");

  function showToast(msg: string) {
    setToast(msg);
    setTimeout(() => {
      setToast((curr) => (curr === msg ? "" : curr));
    }, 2800);
  }

  async function togglePause() {
    setBusy(true);
    try {
      const action = paused ? "resume" : "pause";
      const res = await fetch(`/api/system/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: paused ? undefined : JSON.stringify({ reason: "Paused from dashboard" }),
      });
      if (!res.ok) throw new Error(`Failed to ${action}`);
      showToast(paused ? "Calls are going out again" : "Paused. Calls already on the line will finish");
      router.refresh();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  async function submitDemoLead() {
    if (!leadName.trim()) {
      showToast("Add a name");
      return;
    }
    setBusy(true);
    try {
      const res = await fetch("/api/demo/lead", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: leadName.trim(),
          region: leadRegion,
          consent: leadConsent === "1",
          desired_outcome: leadOutcome || null,
        }),
      });
      const data = (await res.json()) as { status?: string; reason?: string; detail?: string };
      if (!res.ok) throw new Error(data.detail || "Failed to send lead");
      leadDlgRef.current?.close();
      showToast(
        data.status === "blocked"
          ? `Not called: ${data.reason || "blocked"}`
          : "Lead queued"
      );
      router.push("/queue");
      router.refresh();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  async function triggerDemoPayment() {
    setBusy(true);
    try {
      const res = await fetch("/api/demo/payment", { method: "POST" });
      if (!res.ok) throw new Error("Failed to send demo payment");
      showToast("Onboarding call queued");
      router.push("/queue");
      router.refresh();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Action failed");
    } finally {
      setBusy(false);
    }
  }

  async function triggerBrowserTest() {
    setBusy(true);
    try {
      const res = await fetch("/api/browser-test", { method: "POST" });
      const data = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) throw new Error(data.detail || "Browser test unavailable");
      showToast("Browser test ready");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Browser test unavailable");
    } finally {
      setBusy(false);
    }
  }

  const modeSubtitle =
    callMode === "simulate"
      ? "Simulate mode. No real calls are placed."
      : callMode === "test"
        ? "Test mode. Real calls only go to TEST_NUMBERS."
        : "Live outbound AI call operations.";

  return (
    <>
      <header className="site-header">
        <div>
          <div className="header-title-row">
            <h1>Amdari Call System</h1>
            <span className={`mode-badge mode-${callMode}`}>{callMode}</span>
          </div>
          <small>
            {modeSubtitle} Signed in as {userEmail}.
          </small>
        </div>
        <div className="header-actions">
          {callMode === "simulate" && (
            <>
              <button
                className="btn gold sm"
                disabled={busy}
                onClick={() => leadDlgRef.current?.showModal()}
              >
                New lead from the CRM
              </button>
              <button
                className="btn sm"
                disabled={busy}
                onClick={() => void triggerDemoPayment()}
              >
                Payment confirmed
              </button>
            </>
          )}
          {isAdmin && (callMode === "simulate" || callMode === "test") && (
            <button
              className="btn sm"
              disabled={busy}
              onClick={() => void triggerBrowserTest()}
            >
              Test in browser
            </button>
          )}
          {isAdmin && (
            <button className="btn sm" disabled={busy} onClick={() => void togglePause()}>
              {paused ? "Resume calls" : "Pause calls"}
            </button>
          )}
          <form action={signOutAction}>
            <button className="btn sm" type="submit">
              Sign out
            </button>
          </form>
        </div>
      </header>

      <main>
        {paused && (
          <div className="banner" role="alert">
            <span>
              <strong>Calls paused:</strong> {pauseReason || "No new calls are going out."}
            </span>
            {isAdmin && (
              <button className="btn sm" disabled={busy} onClick={() => void togglePause()}>
                Resume calls
              </button>
            )}
          </div>
        )}

        <nav className="tabs" aria-label="Sections">
          {TABS.map((t) => {
            const active = t.href === "/" ? pathname === "/" : pathname.startsWith(t.href);
            const label = t.href === "/queue" && queueCount > 0 ? `${t.label} (${queueCount})` : t.label;
            return (
              <Link
                key={t.href}
                href={t.href}
                className={active ? "on" : undefined}
                aria-current={active ? "page" : undefined}
              >
                {label}
              </Link>
            );
          })}
        </nav>

        {children}
      </main>

      {callMode === "simulate" && (
        <dialog ref={leadDlgRef}>
          <h2>New lead from the CRM</h2>
          <label className="fl">
            <span>Name</span>
            <input
              className="f"
              value={leadName}
              onChange={(e) => setLeadName(e.target.value)}
            />
          </label>
          <label className="fl">
            <span>Region</span>
            <select
              className="f"
              value={leadRegion}
              onChange={(e) => setLeadRegion(e.target.value as "EU" | "NA")}
            >
              <option value="EU">UK and Europe</option>
              <option value="NA">US and Canada</option>
            </select>
          </label>
          <label className="fl">
            <span>How the call goes</span>
            <select
              className="f"
              value={leadOutcome}
              onChange={(e) => setLeadOutcome(e.target.value)}
            >
              <option value="">Surprise me</option>
              {OUTCOME_OPTIONS.map((o) => (
                <option key={o} value={o}>
                  {o}
                </option>
              ))}
            </select>
          </label>
          <label className="fl">
            <span>Agreed to be called</span>
            <select
              className="f"
              value={leadConsent}
              onChange={(e) => setLeadConsent(e.target.value)}
            >
              <option value="1">Yes, ticked on the form</option>
              <option value="0">No</option>
            </select>
          </label>
          <div className="bar" style={{ margin: "18px 0 0" }}>
            <button className="btn main" disabled={busy} onClick={() => void submitDemoLead()}>
              Send
            </button>
            <button className="btn" onClick={() => leadDlgRef.current?.close()}>
              Cancel
            </button>
          </div>
        </dialog>
      )}

      <div className={`toast${toast ? " on" : ""}`} role="status" aria-live="polite">
        {toast}
      </div>
    </>
  );
}
