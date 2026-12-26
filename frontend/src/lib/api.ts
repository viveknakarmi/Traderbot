export type * from "./api-types.generated";

// Use same-origin /api proxy by default so Cloudflare Quick Tunnels & LAN access work with zero CORS issues.
const API_BASE = process.env.NEXT_PUBLIC_API_URL || "";

export async function apiRequest<T>(
  path: string,
  options: { method?: string; body?: unknown; token?: string | null } = {}
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "X-Requested-With": "XMLHttpRequest",
  };
  if (options.token) {
    headers["Authorization"] = `Bearer ${options.token}`;
  }
  const resp = await fetch(`${API_BASE}${path}`, {
    method: options.method || "GET",
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const err = await resp.json();
      detail = err.detail || detail;
    } catch {
      // ignore non-JSON error
    }
    throw new Error(detail);
  }
  return resp.json() as Promise<T>;
}
