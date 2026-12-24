import { NextRequest, NextResponse } from "next/server";
import { apiFetch } from "@/lib/api";
import { requireRouteSession } from "@/lib/auth-guard";
import type { CallDetail } from "@/lib/types";

export async function GET(
  _request: NextRequest,
  context: { params: Promise<{ id: string }> }
) {
  const authResult = await requireRouteSession();
  if (authResult.error) return authResult.error;

  const { id } = await context.params;
  try {
    const detail = await apiFetch<CallDetail>(
      `/internal/calls/${encodeURIComponent(id)}`,
      authResult.user.email
    );
    if (!detail.recording_url) {
      return NextResponse.json({ detail: "No recording available" }, { status: 404 });
    }
    const upstream = await fetch(detail.recording_url, { cache: "no-store" });
    if (!upstream.ok || !upstream.body) {
      return NextResponse.json({ detail: "Recording unavailable" }, { status: 502 });
    }
    const contentType = upstream.headers.get("content-type") || "audio/mpeg";
    return new NextResponse(upstream.body, {
      status: 200,
      headers: {
        "Content-Type": contentType,
        "Cache-Control": "private, no-store",
      },
    });
  } catch (err) {
    const e = err as Error & { status?: number };
    return NextResponse.json({ detail: e.message }, { status: e.status ?? 500 });
  }
}
