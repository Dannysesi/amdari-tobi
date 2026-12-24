"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { RetellWebClient } from "retell-client-js-sdk";
import { Pill } from "@/components/Pill";

type CallState = "idle" | "connecting" | "live" | "ended" | "error";

const PROGRAMMES = [
  "Data Analytics",
  "Project Management",
  "Business Analysis",
  "Cybersecurity",
  "Data Science",
];

export function BrowserTestDialog({
  open,
  defaultName,
  onClose,
}: {
  open: boolean;
  defaultName: string;
  onClose: () => void;
}) {
  const dlgRef = useRef<HTMLDialogElement>(null);
  const clientRef = useRef<RetellWebClient | null>(null);
  const [firstName, setFirstName] = useState(defaultName);
  const [formName, setFormName] = useState("Clarity Session");
  const [programme, setProgramme] = useState("Data Analytics");
  const [agent, setAgent] = useState<"admissions" | "onboarding">("admissions");
  const [state, setState] = useState<CallState>("idle");
  const [muted, setMuted] = useState(false);
  const [callId, setCallId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const dlg = dlgRef.current;
    if (!dlg) return;
    if (open && !dlg.open) {
      dlg.showModal();
    } else if (!open && dlg.open) {
      clientRef.current?.stopCall();
      dlg.close();
    }
  }, [open]);

  useEffect(() => {
    return () => {
      clientRef.current?.stopCall();
    };
  }, []);

  async function startCall() {
    setError(null);
    setState("connecting");
    setMuted(false);
    setCallId(null);

    try {
      const res = await fetch("/api/browser-test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          first_name: firstName.trim() || "Test",
          form_name: formName.trim() || "Clarity Session",
          programme,
          agent,
        }),
      });
      const data = (await res.json()) as {
        call_id?: string;
        provider_call_id?: string;
        access_token?: string;
        transport?: "livekit" | "gateway";
        ice_servers?: RTCIceServer[];
        detail?: string;
      };
      if (!res.ok || !data.access_token) {
        throw new Error(data.detail || "Could not create Retell web call");
      }
      setCallId(data.call_id || null);

      const client = new RetellWebClient();
      clientRef.current = client;
      client.on("call_started", () => setState("live"));
      client.on("call_ended", () => setState("ended"));
      client.on("error", (err: unknown) => {
        setState("error");
        setError(err instanceof Error ? err.message : "Voice connection error");
        client.stopCall();
      });

      await client.startCall({
        accessToken: data.access_token,
        callId: data.provider_call_id,
        transport: data.transport,
        iceServers: data.ice_servers,
      });
    } catch (err) {
      setState("error");
      setError(err instanceof Error ? err.message : "Could not start call");
    }
  }

  function hangUp() {
    clientRef.current?.stopCall();
    setState("ended");
  }

  function toggleMute() {
    const client = clientRef.current;
    if (!client) return;
    if (muted) {
      client.unmute();
      setMuted(false);
    } else {
      client.mute();
      setMuted(true);
    }
  }

  function handleClose() {
    if (state === "live" || state === "connecting") {
      clientRef.current?.stopCall();
    }
    setState("idle");
    setError(null);
    onClose();
  }

  const statePill: Record<CallState, [string, "gr" | "cold" | "ok" | "hot"]> = {
    idle: ["Ready", "gr"],
    connecting: ["Connecting", "cold"],
    live: ["On the call", "ok"],
    ended: ["Ended", "gr"],
    error: ["Error", "hot"],
  };

  return (
    <dialog
      ref={dlgRef}
      onCancel={(e) => {
        e.preventDefault();
        handleClose();
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h2>Test in browser</h2>
        <Pill label={statePill[state][0]} tone={statePill[state][1]} />
      </div>
      <p className="mut sm" style={{ marginTop: 4 }}>
        Runs a real Retell voice call in your browser. It does not dial any phone number and is
        excluded from KPIs, follow-ups, and CRM sync.
      </p>

      {(state === "idle" || state === "ended" || state === "error") && (
        <>
          <label className="fl">
            <span>Agent</span>
            <select
              className="f"
              value={agent}
              onChange={(e) => setAgent(e.target.value as "admissions" | "onboarding")}
            >
              <option value="admissions">Admissions (Tobi)</option>
              <option value="onboarding">Onboarding</option>
            </select>
          </label>
          <label className="fl">
            <span>First name</span>
            <input
              className="f"
              value={firstName}
              onChange={(e) => setFirstName(e.target.value)}
            />
          </label>
          <label className="fl">
            <span>Form name</span>
            <input
              className="f"
              value={formName}
              onChange={(e) => setFormName(e.target.value)}
            />
          </label>
          <label className="fl">
            <span>Programme</span>
            <select
              className="f"
              value={programme}
              onChange={(e) => setProgramme(e.target.value)}
            >
              {PROGRAMMES.map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
          </label>
        </>
      )}

      {error && <p className="err-text" style={{ marginBottom: 12 }}>{error}</p>}

      {state === "ended" && callId && (
        <p className="sm" style={{ marginBottom: 12 }}>
          Call finished. Give Retell a few seconds to post the transcript and analysis, then{" "}
          <Link href={`/calls?id=${encodeURIComponent(callId)}`} onClick={handleClose}>
            view the call details
          </Link>
          .
        </p>
      )}

      <div className="bar" style={{ margin: "18px 0 0" }}>
        {(state === "idle" || state === "ended" || state === "error") && (
          <button className="btn main" onClick={() => void startCall()}>
            Start browser call
          </button>
        )}
        {state === "live" && (
          <button className="btn" onClick={toggleMute}>
            {muted ? "Unmute" : "Mute"}
          </button>
        )}
        {(state === "connecting" || state === "live") && (
          <button className="btn" onClick={hangUp}>
            Hang up
          </button>
        )}
        <button className="btn" onClick={handleClose}>
          Close
        </button>
      </div>
    </dialog>
  );
}
