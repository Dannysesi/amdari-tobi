import { NextRequest, NextResponse } from "next/server";
import { apiFetch } from "@/lib/api";
import { requireRouteSession } from "@/lib/auth-guard";

export async function POST(
  _request: NextRequest,
  context: { params: Promise<{ id: string }> }
) {
  const authResult = await requireRouteSession({ admin: true });
  if (authResult.error) return authResult.error;

  const { id } = await context.params;
  try {
    const data = await apiFetch(
      `/internal/calls/${encodeURIComponent(id)}/resend-to-crm`,
      authResult.user.email,
      { method: "POST" }
    );
    return NextResponse.json(data);
  } catch (err) {
    const e = err as Error & { status?: number };
    return NextResponse.json({ detail: e.message }, { status: e.status ?? 500 });
  }
}
