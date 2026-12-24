import { OverviewView } from "@/components/OverviewView";
import { apiFetch } from "@/lib/api";
import { requirePageSession } from "@/lib/auth-guard";
import type { OverviewData } from "@/lib/types";

export default async function OverviewPage() {
  const user = await requirePageSession();
  const initial = await apiFetch<OverviewData>("/internal/overview", user.email);
  return <OverviewView initial={initial} />;
}
