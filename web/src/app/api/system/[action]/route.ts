import { NextRequest, NextResponse } from "next/server";
import { apiFetch } from "@/lib/api";
import { requireRouteSession } from "@/lib/auth-guard";

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ action: string }> }
) {
  const authResult = await requireRouteSession({ admin: true });
  if (authResult.error) return authResult.error;

  const { action } = await context.params;
  if (action !== "pause" && action !== "resume") {
    return NextResponse.json({ detail: "Not found" }, { status: 404 });
  }
  const body = action === "pause" ? await request.text() : undefined;
  try {
    const data = await apiFetch(`/internal/${action}`, authResult.user.email, {
      method: "POST",
      body: body || undefined,
    });
    return NextResponse.json(data);
  } catch (err) {
    const e = err as Error & { status?: number };
    return NextResponse.json({ detail: e.message }, { status: e.status ?? 500 });
  }
}
