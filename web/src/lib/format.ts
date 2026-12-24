export type Tone = "ok" | "warm" | "hot" | "cold" | "gr";

export const OUTCOME_OPTIONS = [
  "Highly interested",
  "Interested",
  "Needs more information",
  "Undecided",
  "Asked for a person",
  "Callback requested",
  "Not interested",
  "No answer",
  "Wrong number",
] as const;

export const OUTCOME_TONE: Record<string, Tone> = {
  "Highly interested": "ok",
  Interested: "ok",
  "Needs more information": "warm",
  Undecided: "gr",
  "Asked for a person": "hot",
  "Callback requested": "cold",
  "Not interested": "gr",
  "No answer": "gr",
  "Wrong number": "hot",
  "Onboarding explained": "ok",
  "Needs help": "hot",
};

export const STATUS_LABEL: Record<string, string> = {
  dialing: "Calling",
  in_call: "On the phone",
  queued: "Queued",
  needs_review: "Needs review",
  blocked: "Blocked",
  failed: "Failed",
  cancelled: "Cancelled",
  done: "Done",
};

export const STATUS_TONE: Record<string, Tone> = {
  dialing: "ok",
  in_call: "ok",
  queued: "cold",
  needs_review: "hot",
  blocked: "hot",
  failed: "hot",
  cancelled: "gr",
  done: "ok",
};

export function callTypeLabel(type: string): string {
  if (type === "first_call") return "First call";
  if (type === "onboarding") return "Onboarding";
  if (type === "callback") return "Callback";
  if (type === "browser_test") return "Browser test";
  return type;
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "–";
  return d.toLocaleString("en-GB", {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "None";
  const mins = Math.round(seconds / 60);
  if (mins >= 1) return `${mins} min`;
  return `${seconds} sec`;
}

export function formatMoney(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  return `$${value.toFixed(2)}`;
}
