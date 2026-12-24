import { CallsView } from "@/components/CallsView";
import { apiFetch } from "@/lib/api";
import { requirePageSession } from "@/lib/auth-guard";
import type { CallSummary, PaginatedResponse } from "@/lib/types";

export default async function CallsPage({
  searchParams,
}: {
  searchParams: Promise<{ outcome?: string; page?: string; id?: string }>;
}) {
  const user = await requirePageSession();
  const sp = await searchParams;
  const outcome = sp.outcome || "";
  const page = Math.max(1, Number(sp.page || 1) || 1);
  const qs = new URLSearchParams();
  if (outcome) qs.set("outcome", outcome);
  qs.set("page", String(page));

  const initial = await apiFetch<PaginatedResponse<CallSummary>>(
    `/internal/calls?${qs.toString()}`,
    user.email
  );
  return (
    <CallsView
      initial={initial}
      initialOutcome={outcome}
      initialCallId={sp.id || null}
      isAdmin={user.isAdmin}
    />
  );
}
