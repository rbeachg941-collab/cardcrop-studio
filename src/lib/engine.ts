export type EngineConfig = { base: URL; key: string };

export function engineConfig(): EngineConfig | null {
  const raw = process.env.ENGINE_URL?.trim();
  if (!raw) return null;
  const base = new URL(raw.endsWith("/") ? raw : `${raw}/`);
  if (base.protocol !== "https:" && base.protocol !== "http:") {
    throw new Error("ENGINE_URL must use HTTP or HTTPS");
  }
  return { base, key: process.env.ENGINE_API_KEY?.trim() ?? "" };
}

const ROOTS = new Set(["batches", "jobs", "assets", "inventory", "listings", "ebay", "reference"]);
const SEGMENT = /^[A-Za-z0-9_-]{1,80}$/;

/** Only the engine's public API is reachable through the studio, never arbitrary paths. */
export function enginePath(segments: string[]): string | null {
  if (segments.length === 1 && segments[0] === "health") return "health";
  if (segments.length < 2 || segments[0] !== "v1" || !ROOTS.has(segments[1])) return null;
  if (!segments.every((segment) => SEGMENT.test(segment))) return null;
  return segments.join("/");
}

export function engineUrl(config: EngineConfig, path: string, search = ""): URL {
  const url = new URL(path, config.base);
  url.search = search;
  return url;
}

export function engineHeaders(config: EngineConfig, extra: Record<string, string> = {}): Headers {
  const headers = new Headers(extra);
  if (config.key) headers.set("X-Engine-Key", config.key);
  return headers;
}

export async function engineHealth(config: EngineConfig): Promise<boolean> {
  try {
    const response = await fetch(engineUrl(config, "health"), {
      headers: engineHeaders(config),
      signal: AbortSignal.timeout(4000),
      cache: "no-store",
    });
    if (!response.ok) return false;
    const body = (await response.json()) as { ok?: boolean };
    return body.ok === true;
  } catch {
    return false;
  }
}
