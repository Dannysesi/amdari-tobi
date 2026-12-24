import { QueueView } from "@/components/QueueView";
import { apiFetch } from "@/lib/api";
import { requirePageSession } from "@/lib/auth-guard";
import type { OverviewData, QueueData } from "@/lib/types";

export default async function QueuePage() {
  const user = await requirePageSession();
  const [initial, overview] = await Promise.all([
    apiFetch<QueueData>("/internal/queue", user.email),
    apiFetch<OverviewData>("/internal/overview", user.email),
  ]);
  return <QueueView initial={initial} callMode={overview.call_mode} isAdmin={user.isAdmin} />;
}
