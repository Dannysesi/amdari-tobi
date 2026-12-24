import type { Tone } from "@/lib/format";
import { OUTCOME_TONE } from "@/lib/format";

export function Pill({
  label,
  tone,
  wrap,
}: {
  label: string;
  tone?: Tone;
  wrap?: boolean;
}) {
  const resolved = tone ?? OUTCOME_TONE[label] ?? "gr";
  return <span className={`pill ${resolved}${wrap ? " wrap" : ""}`}>{label}</span>;
}
