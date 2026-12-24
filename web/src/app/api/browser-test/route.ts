import { NextRequest, NextResponse } from "next/server";
import { apiFetch } from "@/lib/api";
import { requireRouteSession } from "@/lib/auth-guard";

export async function POST(request: NextRequest) {
  const authResult = await requireRouteSession({ admin: true });
  if (authResult.error) return authResult.error;

  const body = (await request.text()) || "{}";
  try {
    const data = await apiFetch("/internal/browser-test", authResult.user.email, {
      method: "POST",
      body,
    });
    return NextResponse.json(data);
  } catch (err) {
    const e = err as Error & { status?: number };
    return NextResponse.json({ detail: e.message }, { status: e.status ?? 500 });
  }
}
