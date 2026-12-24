import { signOut } from "@/auth";
import { AppShell } from "@/components/AppShell";
import { apiFetch } from "@/lib/api";
import { requirePageSession } from "@/lib/auth-guard";
import type { OverviewData } from "@/lib/types";

export default async function DashboardLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const user = await requirePageSession();
  const overview = await apiFetch<OverviewData>("/internal/overview", user.email);

  async function handleSignOut() {
    "use server";
    await signOut({ redirectTo: "/login" });
  }

  return (
    <AppShell
      callMode={overview.call_mode}
      paused={overview.paused}
      pauseReason={overview.pause_reason}
      queueCount={overview.queue_count}
      userEmail={user.email}
      isAdmin={user.isAdmin}
      signOutAction={handleSignOut}
    >
      {children}
    </AppShell>
  );
}
