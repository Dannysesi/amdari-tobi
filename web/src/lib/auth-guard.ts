import { redirect } from "next/navigation";
import { NextResponse } from "next/server";
import { auth } from "@/auth";
import { isEmailAdmin, isEmailAllowed } from "@/lib/env";

export interface AuthorizedUser {
  email: string;
  name: string | null;
  isAdmin: boolean;
}

export async function getAuthorizedSession(): Promise<AuthorizedUser | null> {
  const session = await auth();
  const email = session?.user?.email?.trim().toLowerCase();
  if (!email || !isEmailAllowed(email)) {
    return null;
  }
  return {
    email,
    name: session?.user?.name ?? null,
    isAdmin: isEmailAdmin(email),
  };
}

export async function requirePageSession(): Promise<AuthorizedUser> {
  const user = await getAuthorizedSession();
  if (!user) {
    redirect("/login");
  }
  return user;
}

export async function requireRouteSession(options?: {
  admin?: boolean;
}): Promise<{ user: AuthorizedUser; error?: undefined } | { user?: undefined; error: NextResponse }> {
  const user = await getAuthorizedSession();
  if (!user) {
    return {
      error: NextResponse.json({ detail: "Unauthorized" }, { status: 401 }),
    };
  }
  if (options?.admin && !user.isAdmin) {
    return {
      error: NextResponse.json({ detail: "Forbidden: admin access required" }, { status: 403 }),
    };
  }
  return { user };
}
