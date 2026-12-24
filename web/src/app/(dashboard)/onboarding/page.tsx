import { OnboardingView } from "@/components/OnboardingView";
import { apiFetch } from "@/lib/api";
import { requirePageSession } from "@/lib/auth-guard";
import type { CallSummary, PaginatedResponse } from "@/lib/types";

export default async function OnboardingPage({
  searchParams,
}: {
  searchParams: Promise<{ page?: string }>;
}) {
  const user = await requirePageSession();
  const sp = await searchParams;
  const page = Math.max(1, Number(sp.page || 1) || 1);
  const initial = await apiFetch<PaginatedResponse<CallSummary>>(
    `/internal/onboarding?page=${page}`,
    user.email
  );
  return <OnboardingView initial={initial} isAdmin={user.isAdmin} />;
}
