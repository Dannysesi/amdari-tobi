import { NextRequest, NextResponse } from "next/server";
import { apiFetch } from "@/lib/api";
import { requireRouteSession } from "@/lib/auth-guard";

const ALLOWED_ACTIONS = new Set(["lead", "payment", "burst", "repeat", "call-now"]);

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ action: string }> }
) {
  const authResult = await requireRouteSession();
  if (authResult.error) return authResult.error;

  const { action } = await context.params;
  if (!ALLOWED_ACTIONS.has(action)) {
    return NextResponse.json({ detail: "Not found" }, { status: 404 });
  }

  let path = `/internal/demo/${action}`;
  let body: string | undefined;
  if (action === "call-now") {
    const payload = (await request.json().catch(() => ({}))) as { call_id?: string };
    if (!payload.call_id) {
      return NextResponse.json({ detail: "call_id required" }, { status: 400 });
    }
    path = `/internal/demo/calls/${encodeURIComponent(payload.call_id)}/call-now`;
  } else {
    body = (await request.text()) || undefined;
  }

  try {
    const data = await apiFetch(path, authResult.user.email, {
      method: "POST",
      body,
    });
    return NextResponse.json(data);
  } catch (err) {
    const e = err as Error & { status?: number };
    return NextResponse.json({ detail: e.message }, { status: e.status ?? 500 });
  }
}
