import { SettingsView } from "@/components/SettingsView";
import { apiFetch } from "@/lib/api";
import { requirePageSession } from "@/lib/auth-guard";
import type { SettingsData } from "@/lib/types";

export default async function SettingsPage() {
  const user = await requirePageSession();
  const initial = await apiFetch<SettingsData>("/internal/settings", user.email);
  return <SettingsView initial={initial} isAdmin={user.isAdmin} />;
}
