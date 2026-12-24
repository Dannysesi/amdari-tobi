import { NextRequest, NextResponse } from "next/server";
import { apiFetch } from "@/lib/api";
import { requireRouteSession } from "@/lib/auth-guard";

const ALLOWED_SECTIONS = new Set([
  "overview",
  "calls",
  "followups",
  "onboarding",
  "queue",
  "events",
  "settings",
  "health",
]);

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ section: string }> }
) {
  const authResult = await requireRouteSession();
  if (authResult.error) return authResult.error;

  const { section } = await context.params;
  if (!ALLOWED_SECTIONS.has(section)) {
    return NextResponse.json({ detail: "Not found" }, { status: 404 });
  }

  const query = request.nextUrl.searchParams.toString();
  const path = query ? `/internal/${section}?${query}` : `/internal/${section}`;
  try {
    const data = await apiFetch(path, authResult.user.email);
    return NextResponse.json(data);
  } catch (err) {
    const e = err as Error & { status?: number };
    return NextResponse.json({ detail: e.message }, { status: e.status ?? 500 });
  }
}
