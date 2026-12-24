import { getApiConfig } from "@/lib/env";

export async function apiFetch<T>(
  path: string,
  userEmail: string,
  init?: RequestInit
): Promise<T> {
  const { apiUrl, internalApiKey } = getApiConfig();
  const headers = new Headers(init?.headers);
  headers.set("X-Internal-Api-Key", internalApiKey);
  headers.set("X-User-Email", userEmail);
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(`${apiUrl}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });

  if (!res.ok) {
    let message = `API error ${res.status}`;
    try {
      const data = (await res.json()) as { detail?: unknown };
      if (typeof data.detail === "string") {
        message = data.detail;
      } else if (Array.isArray(data.detail) && data.detail[0]?.msg) {
        message = String(data.detail[0].msg);
      }
    } catch {
      // Keep default status message
    }
    const err = new Error(message) as Error & { status?: number };
    err.status = res.status;
    throw err;
  }

  return (await res.json()) as T;
}
