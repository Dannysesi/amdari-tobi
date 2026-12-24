function parseEmailList(raw: string | undefined): Set<string> {
  if (!raw) return new Set();
  return new Set(
    raw
      .split(",")
      .map((s) => s.trim().toLowerCase())
      .filter(Boolean)
  );
}

export function getAdminEmails(): Set<string> {
  return parseEmailList(process.env.ADMIN_EMAILS);
}

export function getAllowedEmails(): Set<string> {
  const allowed = parseEmailList(process.env.ALLOWED_EMAILS);
  for (const admin of getAdminEmails()) {
    allowed.add(admin);
  }
  return allowed;
}

export function isEmailAllowed(email: string | null | undefined): boolean {
  if (!email) return false;
  return getAllowedEmails().has(email.trim().toLowerCase());
}

export function isEmailAdmin(email: string | null | undefined): boolean {
  if (!email) return false;
  return getAdminEmails().has(email.trim().toLowerCase());
}

export function getApiConfig(): { apiUrl: string; internalApiKey: string } {
  const apiUrl = (process.env.API_URL || "http://localhost:8000").replace(/\/$/, "");
  const internalApiKey = process.env.INTERNAL_API_KEY || "";
  if (!internalApiKey) {
    throw new Error("INTERNAL_API_KEY is not configured for web server");
  }
  return { apiUrl, internalApiKey };
}
