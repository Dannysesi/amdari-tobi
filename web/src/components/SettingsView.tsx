"use client";

import { useState } from "react";
import { Pill } from "@/components/Pill";
import type { SettingsData } from "@/lib/types";

const KNOW: Array<[string, string, "warm" | "cold" | "hot"]> = [
  ["Programmes and Clarity sessions", "Needs approved text", "warm"],
  ["Onboarding steps", "Needs approved text", "warm"],
  ["Fees", "Passes to a person", "cold"],
  ["Sponsorship", "Passes to a person", "cold"],
  ["Job guarantees", "Never", "hot"],
];

const COUNTRY_OPTIONS = [
  { code: "GB", label: "United Kingdom (GB)" },
  { code: "IE", label: "Ireland (IE)" },
  { code: "NG", label: "Nigeria (NG)" },
  { code: "US", label: "United States (US)" },
  { code: "CA", label: "Canada (CA)" },
];

export function SettingsView({
  initial,
  isAdmin,
}: {
  initial: SettingsData;
  isAdmin: boolean;
}) {
  const [maxLines, setMaxLines] = useState(initial.max_lines);
  const [naStart, setNaStart] = useState(initial.na_start);
  const [maxAttempts, setMaxAttempts] = useState(initial.max_attempts);
  const [enabledCountries, setEnabledCountries] = useState<string[]>(initial.enabled_countries);
  const [phoneRates, setPhoneRates] = useState<Record<string, string>>(() => {
    const out: Record<string, string> = {};
    for (const c of ["GB", "NG", "US", "CA"]) {
      out[c] = initial.phone_rates[c] !== undefined ? String(initial.phone_rates[c]) : "";
    }
    return out;
  });
  const [openingLine, setOpeningLine] = useState(initial.opening_line);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState("");

  function showToast(msg: string) {
    setToast(msg);
    setTimeout(() => setToast((curr) => (curr === msg ? "" : curr)), 2600);
  }

  function toggleCountry(code: string) {
    setEnabledCountries((prev) =>
      prev.includes(code) ? prev.filter((c) => c !== code) : [...prev, code].sort()
    );
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setError(null);

    if (!openingLine.includes("{name}")) {
      setError("Opening line must contain {name}.");
      return;
    }
    if (!openingLine.toLowerCase().includes("ai")) {
      setError("Opening line must mention AI.");
      return;
    }
    if (!openingLine.toLowerCase().includes("recorded")) {
      setError("Opening line must say the call is recorded.");
      return;
    }

    const numericRates: Record<string, number> = {};
    for (const [code, val] of Object.entries(phoneRates)) {
      if (val.trim() !== "") {
        const parsed = Number(val);
        if (Number.isNaN(parsed) || parsed < 0) {
          setError(`Phone rate for ${code} must be a non-negative number.`);
          return;
        }
        numericRates[code] = parsed;
      }
    }

    setSaving(true);
    try {
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          max_lines: maxLines,
          na_start: `${naStart}:00`,
          max_attempts: maxAttempts,
          enabled_countries: enabledCountries,
          phone_rates: numericRates,
          opening_line: openingLine,
        }),
      });
      const data = (await res.json()) as { detail?: string };
      if (!res.ok) throw new Error(data.detail || "Could not save settings");
      showToast("Saved. New calls use these rules.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save settings");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="two">
      <form className="card" onSubmit={(e) => void save(e)}>
        <h2>Calling rules</h2>
        {!isAdmin && (
          <p className="mut sm" style={{ marginTop: 6 }}>
            Read-only view. Only admins can change calling rules.
          </p>
        )}

        <label className="fl">
          <span>Calls at the same time</span>
          <select
            className="f"
            value={maxLines}
            disabled={!isAdmin}
            onChange={(e) => setMaxLines(Number(e.target.value))}
          >
            {[1, 3, 5, 10].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>

        <label className="fl">
          <span>US and Canada calls start (Nigerian time)</span>
          <select
            className="f"
            value={naStart}
            disabled={!isAdmin}
            onChange={(e) => setNaStart(e.target.value)}
          >
            <option value="17:00">17:00</option>
            <option value="18:00">18:00</option>
          </select>
        </label>

        <label className="fl">
          <span>Maximum attempts per lead</span>
          <select
            className="f"
            value={maxAttempts}
            disabled={!isAdmin}
            onChange={(e) => setMaxAttempts(Number(e.target.value))}
          >
            {[1, 2, 3, 4, 5].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>

        <div className="fl" style={{ margin: "14px 0" }}>
          <span style={{ display: "block", color: "var(--mut)", fontSize: "13.5px" }}>
            Enabled countries (live mode)
          </span>
          <div className="checks">
            {COUNTRY_OPTIONS.map((c) => (
              <label key={c.code}>
                <input
                  type="checkbox"
                  disabled={!isAdmin}
                  checked={enabledCountries.includes(c.code)}
                  onChange={() => toggleCountry(c.code)}
                />
                {c.label}
              </label>
            ))}
          </div>
        </div>

        <div style={{ margin: "14px 0" }}>
          <span style={{ display: "block", color: "var(--mut)", fontSize: "13.5px" }}>
            Phone line rates (USD per minute)
          </span>
          <div className="rate-grid">
            {["GB", "NG", "US", "CA"].map((code) => (
              <label key={code} className="sm">
                <span className="mut">{code}</span>
                <input
                  className="f"
                  style={{ width: "100%", marginTop: 4 }}
                  type="number"
                  min="0"
                  step="0.0001"
                  disabled={!isAdmin}
                  placeholder="Not set"
                  value={phoneRates[code] ?? ""}
                  onChange={(e) =>
                    setPhoneRates((prev) => ({ ...prev, [code]: e.target.value }))
                  }
                />
              </label>
            ))}
          </div>
        </div>

        <label className="fl">
          <span>Opening line. {"{name}"} fills in by itself; must include AI and recorded</span>
          <textarea
            className="f"
            disabled={!isAdmin}
            value={openingLine}
            onChange={(e) => setOpeningLine(e.target.value)}
          />
        </label>

        <p className="mut sm" style={{ marginBottom: 12 }}>
          UK and Europe calls run {initial.eu_start} to {initial.eu_end} Nigerian time. Every call
          must also fall between 09:00 and 20:00 in every timezone mapped to the phone number. The
          US and Canada stay switched off until Amdari&apos;s lawyer approves the consent wording.
        </p>

        {error && <p className="err-text">{error}</p>}

        {isAdmin && (
          <button className="btn main" type="submit" disabled={saving} style={{ marginTop: 8 }}>
            {saving ? "Saving..." : "Save settings"}
          </button>
        )}
      </form>

      <div className="card">
        <h2>What it may talk about</h2>
        <div style={{ marginTop: 6 }}>
          {KNOW.map(([topic, label, tone]) => (
            <div className="row" key={topic}>
              <span>{topic}</span>
              <Pill label={label} tone={tone} />
            </div>
          ))}
        </div>
      </div>

      <div className={`toast${toast ? " on" : ""}`} role="status">
        {toast}
      </div>
    </div>
  );
}
