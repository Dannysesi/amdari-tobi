import { FollowupsView } from "@/components/FollowupsView";
import { apiFetch } from "@/lib/api";
import { requirePageSession } from "@/lib/auth-guard";
import type { CallSummary, PaginatedResponse } from "@/lib/types";

export default async function FollowupsPage({
  searchParams,
}: {
  searchParams: Promise<{ page?: string }>;
}) {
  const user = await requirePageSession();
  const sp = await searchParams;
  const page = Math.max(1, Number(sp.page || 1) || 1);
  const initial = await apiFetch<PaginatedResponse<CallSummary>>(
    `/internal/followups?page=${page}`,
    user.email
  );
  return <FollowupsView initial={initial} isAdmin={user.isAdmin} />;
}
