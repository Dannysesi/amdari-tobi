import { EventsView } from "@/components/EventsView";
import { apiFetch } from "@/lib/api";
import { requirePageSession } from "@/lib/auth-guard";
import type { EventRow, OverviewData, PaginatedResponse } from "@/lib/types";

export default async function EventsPage({
  searchParams,
}: {
  searchParams: Promise<{ page?: string }>;
}) {
  const user = await requirePageSession();
  const sp = await searchParams;
  const page = Math.max(1, Number(sp.page || 1) || 1);
  const [initial, overview] = await Promise.all([
    apiFetch<PaginatedResponse<EventRow>>(`/internal/events?page=${page}`, user.email),
    apiFetch<OverviewData>("/internal/overview", user.email),
  ]);
  return <EventsView initial={initial} callMode={overview.call_mode} />;
}
